"""Final offline comparison. Keep the original baseline and the pre-rebind replay intact."""
import argparse
import shutil
from pathlib import Path

import replay_run as run

BASE = run.OUT
FINAL = BASE.parent / 'replay-final'
CANDIDATE = BASE.parent / 'candidate-final'
HERE = Path(__file__).resolve().parent


def inputs():
    """Reuse only byte-identical, already verified controls."""
    FINAL.mkdir(exist_ok=True)
    for group in ('release', 'current', 'inputs'):
        (FINAL/group).mkdir(exist_ok=True)
        for path in (BASE/group).glob('*.json*'):
            dest = FINAL/group/path.name
            if not dest.exists():
                shutil.copyfile(path, dest)
            if run.sha(dest) != run.sha(path):
                raise ValueError(f'Control changed: {path}')
    shutil.copyfile(BASE/'sources.json', FINAL/'sources.json')


def install(*, review_timing=True):
    import evidence, fixaxis, fix167
    evidence.install()
    fixaxis.install()
    fix167.install()
    if review_timing:
        import death415
        death415.install()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--products', nargs='+', type=int)
    parser.add_argument('--summary', action='store_true')
    args = parser.parse_args()
    if args.prepare or not (FINAL/'sources.json').is_file():
        inputs()
    run.OUT = FINAL
    ids = sorted(map(int, run.read(FINAL/'sources.json')['products']))
    if args.prepare and not args.products and not args.summary:
        return
    selected = args.products or ids
    if not set(selected).issubset(ids):
        parser.error('Product outside the 31-product control set')
    root = CANDIDATE/'published'
    if not args.summary:
        run.run('candidate',root,selected)
    if args.summary or (len(selected)==len(ids)):
        from replay_diff import report
        report(ids,root)


if __name__ == '__main__':
    main()
