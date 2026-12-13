"""Two invocations make the reference boundary explicit and auditable."""
import argparse
from hashlib import sha256
import json
from pathlib import Path


def save(path, payload):
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2).encode('utf8')
    with path.open('xb') as stream:
        stream.write(data)
    return sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='stage', required=True)
    build = commands.add_parser('freeze')
    build.add_argument('pdf', type=Path)
    build.add_argument('reference', type=Path)
    repair = commands.add_parser('revise')
    repair.add_argument('pdf', type=Path)
    repair.add_argument('saved', type=Path)
    repair.add_argument('revision', type=Path)
    check = commands.add_parser('check')
    check.add_argument('reference', type=Path)
    check.add_argument('sha256')
    check.add_argument('candidate', type=Path)
    check.add_argument('report', type=Path)
    prep = commands.add_parser('picture-prepare')
    prep.add_argument('pdf', type=Path)
    prep.add_argument('folder', type=Path)
    pic = commands.add_parser('picture-freeze')
    pic.add_argument('pdf', type=Path)
    pic.add_argument('reviews', type=Path)
    pic.add_argument('reference', type=Path)
    fix = commands.add_parser('picture-revise')
    fix.add_argument('pdf', type=Path)
    fix.add_argument('saved', type=Path)
    fix.add_argument('revision', type=Path)
    audit = commands.add_parser('picture-check')
    audit.add_argument('reference', type=Path)
    audit.add_argument('sha256')
    audit.add_argument('candidate', type=Path)
    audit.add_argument('report', type=Path)
    args = parser.parse_args()
    if args.stage == 'picture-prepare':
        from .picture_source import prepare
        record = prepare(args.pdf.read_bytes(), args.folder)
        print(save(args.folder/'source.json', record))
        return 2 if record['issues'] else 0
    if args.stage == 'picture-freeze':
        from tempfile import TemporaryDirectory
        from .picture_source import prepare, freeze
        with TemporaryDirectory() as temp:
            source = prepare(args.pdf.read_bytes(), Path(temp)/'render')
            review = json.loads(args.reviews.read_bytes())
            print(save(args.reference, freeze(source, review)))
        return 0
    if args.stage == 'picture-revise':
        from .picture_revision import revise_picture
        print(save(args.revision, revise_picture(args.pdf.read_bytes(), args.saved.read_bytes())))
        return 0
    if args.stage == 'picture-check':
        from .picture_check import check_picture
        report = check_picture(args.reference.read_bytes(), args.sha256, args.candidate.read_bytes())
        save(args.report, report)
        print(json.dumps({k:v for k,v in report.items() if k not in ('details','issues')}))
        return 0 if report['status']=='pass' else 2
    if args.stage == 'revise':
        from .repair import revise
        print(save(args.revision, revise(args.pdf.read_bytes(), args.saved.read_bytes())))
        return 0
    if args.stage == 'freeze':
        from .source import rebuild
        print(save(args.reference, rebuild(args.pdf.read_bytes())))
        return 0
    from .compare import check_frozen
    report = check_frozen(args.reference.read_bytes(), args.sha256, args.candidate.read_bytes())
    save(args.report, report)
    print(json.dumps({k: v for k, v in report.items() if k != 'issues'}))
    return 0 if report['status'] == 'pass' else 2


if __name__ == '__main__':
    raise SystemExit(main())
