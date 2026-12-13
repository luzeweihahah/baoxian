"""Optional offline inventory of a frozen release's registered columns. No trials or publication."""
from argparse import ArgumentParser, Namespace
from collections import Counter
import gc
import gzip
import json
from pathlib import Path

from trace_column import source_check, table_for, trace


def scan(root, pid, handoff, counts, issues):
    with gzip.open(root / 'published' / f'{pid}.json.gz', 'rb') as f:
        snapshot = json.load(f)['snapshot']
    args = Namespace(product=pid, table=None, column=None, case=None, branch=None,
                     year=None, archive_root=None, handoff=None)
    tables = trace(snapshot, args)['tables']
    registration = snapshot['full_illustration_registration']['registration']
    checked = set()
    counts['products'] += 1
    if not tables:
        issues.append(dict(product=pid, error='登记没有演示表'))
    for item in tables:
        args.table, args.case = item['table'], item['case']
        try:
            spec = trace(snapshot, args)
            if handoff:
                ref = table_for(registration['tables'], args.table, args.case)['source_ref']
                if ref not in checked:
                    state = source_check(handoff, pid, registration['sources'][ref])
                    counts[state['layout_relation']] += 1
                    checked.add(ref)
        except (KeyError, ValueError, OSError) as exc:
            issues.append(dict(product=pid, table=args.table, case=args.case, error=str(exc)))
            continue
        counts['tables'] += 1
        for col in spec['columns']:
            args.column = col['column_key']
            try:
                record = trace(snapshot, args)
                counts['columns'] += 1
                counts[record['binding']['kind']] += 1
                if 'formula' in record:
                    via = record['formula']['via']
                    counts[via + '_formulas'] += 1
                    for branch in record['formula']['branches']:
                        args.branch = branch
                        trace(snapshot, args)
                        counts['branch_references'] += 1
            except (KeyError, ValueError) as exc:
                issues.append(dict(product=pid, table=args.table, case=args.case,
                                   column=args.column, branch=args.branch, error=str(exc)))
            finally:
                args.column = args.branch = None


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot-root', type=Path, required=True)
    parser.add_argument('--handoff', type=Path)
    parser.add_argument('--product', type=int, help='Limit to one product in the frozen bundle')
    opts = parser.parse_args()
    files = sorted((opts.snapshot_root / 'published').glob('*.json.gz'))
    ids = [opts.product] if opts.product is not None else [int(f.name.split('.')[0]) for f in files]
    if not ids:
        parser.error('No frozen product snapshots found under published/')
    counts, issues = Counter(), []
    for pid in ids:
        try:
            scan(opts.snapshot_root, pid, opts.handoff, counts, issues)
        except (KeyError, ValueError, OSError) as exc:
            issues.append(dict(product=pid, error=str(exc)))
        gc.collect()
    print(json.dumps(dict(selected=len(ids), counts=counts, issue_count=len(issues),
                          first_issues=issues[:5]), ensure_ascii=False, indent=2))
    return 1 if issues else 0


if __name__ == '__main__':
    raise SystemExit(main())
